from __future__ import annotations

import io
import json
import os
import sys
import traceback
import unittest
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import trace

from tools import Artifact, ArtifactRegister, WorkspaceManager


@dataclass
class TestsValidationConfig:
    enabled: bool = True
    output_dir: str | Path = ".mas/test_validation"
    tests_weight: float = 0.5
    coverage_weight: float = 0.5
    fail_on_no_tests: bool = True
    tests_pattern: str = "test*.py"
    tests_directories: list[str] = field(default_factory=lambda: ["tests", "test"])

    @classmethod
    def model_validate(cls, value: Any) -> "TestsValidationConfig":
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if not isinstance(value, dict):
            raise TypeError("Tests validation config must be a dict")
        return cls(**value)


@dataclass
class TestsValidationResult:
    status: str
    score: float | None = None
    tests_run: int = 0
    tests_passed: int = 0
    tests_failed: int = 0
    tests_skipped: int = 0
    coverage_ratio: float | None = None
    executed_lines: int = 0
    executable_lines: int = 0
    stdout_path: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def model_dump(self, mode: str = "python") -> dict[str, Any]:
        return asdict(self)

    def model_dump_json(self, indent: int | None = None) -> str:
        return json.dumps(self.model_dump(), indent=indent, ensure_ascii=False)


class TestsValidator:
    IGNORED_DIR_NAMES = {
        ".git",
        ".mas",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        "tests",
        "test",
    }

    def __init__(
        self,
        workspace: WorkspaceManager,
        artifact_register: ArtifactRegister,
    ) -> None:
        self.workspace = workspace
        self.artifact_register = artifact_register

    def validate_stage_artifact(
        self,
        stage: Any,
        artifact: Artifact | None,
        config: TestsValidationConfig | None = None,
    ) -> dict[str, Any]:
        config = config or TestsValidationConfig()
        details: dict[str, Any] = {}
        current_snapshot: Artifact | None = None
        try:
            if artifact is not None:
                details["artifact_id"] = artifact.message_id
                details["artifact_hash"] = artifact.hash
                current_snapshot = self.artifact_register.snapshot(
                    description=(
                        "temporary snapshot before test validation; "
                        f"stage={stage.role.value}; artifact={artifact.message_id}"
                    ),
                )
                self.artifact_register.restore(artifact)

            result = self.run(config)
            result_details = result.model_dump(mode="json")
            result_details.update(details)
            return {
                "stage": stage.role.value,
                "metric": "test_coverage",
                "score": result.score,
                "status": result.status,
                "details": result_details,
            }
        except Exception as exc:
            return {
                "stage": stage.role.value,
                "metric": "test_coverage",
                "score": None,
                "status": "error",
                "details": {**details, "error": str(exc)},
            }
        finally:
            if current_snapshot is not None:
                self.artifact_register.restore(current_snapshot)

    def run(self, config: TestsValidationConfig | None = None) -> TestsValidationResult:
        config = config or TestsValidationConfig()
        workspace_root = self.workspace.root
        output_dir = self._resolve_output_dir(config.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = output_dir / "tests_validator.log"

        if not config.enabled:
            return TestsValidationResult(
                status="skipped",
                stdout_path=str(stdout_path),
                details={"reason": "tests validation is disabled"},
            )

        if not self._is_python_workspace():
            return TestsValidationResult(
                status="skipped",
                stdout_path=str(stdout_path),
                details={"reason": "workspace is not recognized as a Python application"},
            )

        suite, discovered_paths = self._discover_suite(config)
        total_tests = suite.countTestCases()
        if total_tests == 0:
            status = "failed" if config.fail_on_no_tests else "skipped"
            return TestsValidationResult(
                status=status,
                score=0.0 if config.fail_on_no_tests else None,
                stdout_path=str(stdout_path),
                details={
                    "reason": "no tests were discovered",
                    "tests_pattern": config.tests_pattern,
                    "tests_directories": config.tests_directories,
                    "discovered_paths": discovered_paths,
                },
            )

        stream = io.StringIO()
        source_files = self._source_files()
        executable_lines_by_file = self._executable_lines(source_files)
        tracer = trace.Trace(count=1, trace=0)

        with self._workspace_import_context():
            result = tracer.runfunc(
                lambda: unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
            )

        output_text = stream.getvalue()
        stdout_path.write_text(output_text, encoding="utf-8")

        counts = tracer.results().counts
        coverage = self._coverage_ratio(counts, executable_lines_by_file)
        passed = self._tests_passed(result)
        failed = self._tests_failed(result)
        skipped = len(result.skipped)
        tests_ratio = passed / total_tests if total_tests else 0.0
        score = self._weighted_score(
            tests_ratio=tests_ratio,
            coverage_ratio=coverage["coverage_ratio"],
            tests_weight=config.tests_weight,
            coverage_weight=config.coverage_weight,
        )
        status = "passed" if result.wasSuccessful() else "failed"

        return TestsValidationResult(
            status=status,
            score=score,
            tests_run=total_tests,
            tests_passed=passed,
            tests_failed=failed,
            tests_skipped=skipped,
            coverage_ratio=coverage["coverage_ratio"],
            executed_lines=coverage["executed_lines"],
            executable_lines=coverage["executable_lines"],
            stdout_path=str(stdout_path),
            details={
                "tests_ratio": tests_ratio,
                "coverage_percent": None
                if coverage["coverage_ratio"] is None
                else round(coverage["coverage_ratio"] * 100, 2),
                "discovered_paths": discovered_paths,
                "source_files": [path.relative_to(workspace_root).as_posix() for path in source_files],
                "failures": self._result_entries(result.failures),
                "errors": self._result_entries(result.errors),
                "skipped": self._result_entries(result.skipped),
                "expected_failures": self._result_entries(result.expectedFailures),
                "unexpected_successes": [str(test) for test in result.unexpectedSuccesses],
            },
        )

    def _discover_suite(self, config: TestsValidationConfig) -> tuple[unittest.TestSuite, list[str]]:
        loader = unittest.defaultTestLoader
        suite = unittest.TestSuite()
        discovered_paths: list[str] = []

        with self._workspace_import_context():
            for relative_dir in config.tests_directories:
                candidate = self.workspace.resolve(relative_dir)
                if not candidate.exists() or not candidate.is_dir():
                    continue
                discovered_paths.append(candidate.relative_to(self.workspace.root).as_posix())
                suite.addTests(
                    loader.discover(
                        start_dir=str(candidate),
                        pattern=config.tests_pattern,
                        top_level_dir=str(self.workspace.root),
                    )
                )

            if not discovered_paths:
                discovered_paths.append(".")
                suite = loader.discover(
                    start_dir=str(self.workspace.root),
                    pattern=config.tests_pattern,
                    top_level_dir=str(self.workspace.root),
                )

        return suite, discovered_paths

    def _is_python_workspace(self) -> bool:
        markers = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")
        if any(self.workspace.resolve(marker).exists() for marker in markers):
            return True
        return any(self._is_source_candidate(path) for path in self.workspace.root.rglob("*.py"))

    def _source_files(self) -> list[Path]:
        src_dir = self.workspace.resolve("src")
        if src_dir.exists():
            return sorted(path for path in src_dir.rglob("*.py") if path.is_file())
        return sorted(
            path
            for path in self.workspace.root.rglob("*.py")
            if path.is_file() and self._is_source_candidate(path)
        )

    def _is_source_candidate(self, path: Path) -> bool:
        relative_parts = path.relative_to(self.workspace.root).parts
        return not any(part in self.IGNORED_DIR_NAMES for part in relative_parts)

    def _executable_lines(self, source_files: list[Path]) -> dict[Path, set[int]]:
        executable_lines: dict[Path, set[int]] = {}
        for path in source_files:
            try:
                line_map = trace._find_executable_linenos(str(path))
            except Exception:
                executable_lines[path.resolve()] = set()
                continue
            executable_lines[path.resolve()] = set(line_map)
        return executable_lines

    def _coverage_ratio(
        self,
        counts: dict[tuple[str, int], int],
        executable_lines_by_file: dict[Path, set[int]],
    ) -> dict[str, Any]:
        executed_lines_by_file: dict[Path, set[int]] = {}
        for (filename, lineno), count in counts.items():
            if count <= 0:
                continue
            path = Path(filename).resolve()
            if path not in executable_lines_by_file:
                continue
            if lineno not in executable_lines_by_file[path]:
                continue
            executed_lines_by_file.setdefault(path, set()).add(lineno)

        executed_lines = sum(len(lines) for lines in executed_lines_by_file.values())
        executable_lines = sum(len(lines) for lines in executable_lines_by_file.values())
        coverage_ratio = None if executable_lines == 0 else executed_lines / executable_lines
        return {
            "coverage_ratio": coverage_ratio,
            "executed_lines": executed_lines,
            "executable_lines": executable_lines,
        }

    def _weighted_score(
        self,
        *,
        tests_ratio: float,
        coverage_ratio: float | None,
        tests_weight: float,
        coverage_weight: float,
    ) -> float:
        tests_weight = max(0.0, tests_weight)
        coverage_weight = max(0.0, coverage_weight)
        total_weight = tests_weight + coverage_weight
        if total_weight == 0:
            return tests_ratio

        normalized_tests_weight = tests_weight / total_weight
        normalized_coverage_weight = coverage_weight / total_weight
        coverage_component = 0.0 if coverage_ratio is None else coverage_ratio
        score = (
            normalized_tests_weight * tests_ratio
            + normalized_coverage_weight * coverage_component
        )
        return max(0.0, min(1.0, score))

    def _tests_passed(self, result: unittest.TestResult) -> int:
        non_passed = (
            len(result.failures)
            + len(result.errors)
            + len(result.skipped)
            + len(result.expectedFailures)
            + len(result.unexpectedSuccesses)
        )
        return max(0, result.testsRun - non_passed)

    def _tests_failed(self, result: unittest.TestResult) -> int:
        return (
            len(result.failures)
            + len(result.errors)
            + len(result.expectedFailures)
            + len(result.unexpectedSuccesses)
        )

    def _result_entries(self, entries: list[Any]) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        for entry in entries:
            if len(entry) >= 2:
                result.append({"test": str(entry[0]), "message": str(entry[1])})
            else:
                result.append({"value": str(entry)})
        return result

    def _resolve_output_dir(self, output_dir: str | Path) -> Path:
        path = Path(output_dir)
        return path if path.is_absolute() else self.workspace.root / path

    @contextmanager
    def _workspace_import_context(self) -> Any:
        workspace_root = self.workspace.root
        previous_cwd = Path.cwd()
        previous_sys_path = list(sys.path)
        before_modules = set(sys.modules)
        src_dir = workspace_root / "src"
        try:
            os.chdir(workspace_root)
            sys.path.insert(0, str(workspace_root))
            if src_dir.exists():
                sys.path.insert(0, str(src_dir))
            yield
        finally:
            os.chdir(previous_cwd)
            sys.path[:] = previous_sys_path
            self._cleanup_workspace_modules(before_modules)

    def _cleanup_workspace_modules(self, before_modules: set[str]) -> None:
        for module_name in list(sys.modules):
            if module_name in before_modules:
                continue
            module = sys.modules.get(module_name)
            module_file = getattr(module, "__file__", None)
            if not module_file:
                continue
            try:
                Path(module_file).resolve().relative_to(self.workspace.root)
            except Exception:
                continue
            sys.modules.pop(module_name, None)


def main() -> None:
    workspace = WorkspaceManager(Path.cwd())
    artifact_register = ArtifactRegister(workspace.root)
    validator = TestsValidator(workspace=workspace, artifact_register=artifact_register)
    try:
        result = validator.run()
    except Exception as exc:
        payload = {
            "status": "error",
            "score": None,
            "details": {
                "error": str(exc),
                "traceback": traceback.format_exc(),
            },
        }
    else:
        payload = result.model_dump(mode="json")
    print(json.dumps(payload, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
