from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib import error, request

from validation.human_eval import HumanEvalOpenAICompatibleModel


DEFAULT_MBPP_DATASET_URL = (
    "https://raw.githubusercontent.com/google-research/google-research/master/mbpp/sanitized-mbpp.json"
)


@dataclass
class MBPPValidationConfig:
    enabled: bool = True
    dataset_path: str | Path | None = None
    dataset_url: str = DEFAULT_MBPP_DATASET_URL
    output_dir: str | Path = ".mas/mbpp"
    task_ids: list[int] = field(default_factory=list)
    sample_size: int | None = None
    shuffle: bool = False
    random_seed: int = 42
    pass_threshold: float | None = None
    model: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None

    @classmethod
    def model_validate(cls, value: Any) -> "MBPPValidationConfig":
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if not isinstance(value, dict):
            raise TypeError("MBPP validation config must be a dict")
        return cls(**value)


class MBPPValidator:
    def __init__(self, workspace_root: Path, runtime: dict[str, Any] | None = None) -> None:
        self.workspace_root = workspace_root
        self.runtime = runtime or {}

    def validate_stage(self, stage: Any, config: MBPPValidationConfig | None = None) -> dict[str, Any]:
        config = config or MBPPValidationConfig()
        output_dir = self._resolve_output_dir(config.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        if not config.enabled:
            return self._result(
                stage=stage.role.value,
                score=None,
                status="skipped",
                details={"reason": "MBPP validation is disabled"},
            )

        try:
            dataset = self._load_dataset(config)
            tasks = self._select_tasks(dataset, config)
            llm = HumanEvalOpenAICompatibleModel(
                model=config.model or self._required_runtime("model"),
                api_key=config.api_key or self._required_runtime("api_key"),
                base_url=config.base_url or self.runtime.get("base_url"),
                temperature=config.temperature
                if config.temperature is not None
                else float(self.runtime.get("temperature", 0.0) or 0.0),
                max_output_tokens=config.max_output_tokens or self.runtime.get("max_output_tokens"),
            )
            task_results = [self._evaluate_task(llm, task) for task in tasks]
            results_path = output_dir / "results.json"
            results_path.write_text(
                json.dumps(task_results, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            passed = sum(1 for item in task_results if item["passed"])
            score = passed / len(task_results) if task_results else None
            status = self._status_for_score(score, config.pass_threshold)
            return self._result(
                stage=stage.role.value,
                score=score,
                status=status,
                details={
                    "dataset_path": str(self._materialized_dataset_path(output_dir, config)),
                    "tasks_count": len(task_results),
                    "passed_tasks": passed,
                    "failed_tasks": len(task_results) - passed,
                    "pass_threshold": config.pass_threshold,
                    "results_path": str(results_path),
                    "task_ids": [item["task_id"] for item in task_results],
                },
            )
        except Exception as exc:
            return self._result(
                stage=stage.role.value,
                score=None,
                status="error",
                details={"error": str(exc), "config": asdict(config)},
            )

    def _load_dataset(self, config: MBPPValidationConfig) -> list[dict[str, Any]]:
        dataset_path = self._dataset_path(config)
        if dataset_path.exists():
            return json.loads(dataset_path.read_text(encoding="utf-8"))

        dataset_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with request.urlopen(config.dataset_url, timeout=120) as response:
                payload = response.read().decode("utf-8")
        except error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Failed to download MBPP dataset from {config.dataset_url}: HTTP {exc.code}: {body}"
            ) from exc
        except error.URLError as exc:
            raise RuntimeError(f"Failed to download MBPP dataset from {config.dataset_url}: {exc.reason}") from exc

        dataset_path.write_text(payload, encoding="utf-8")
        return json.loads(payload)

    def _select_tasks(self, dataset: list[dict[str, Any]], config: MBPPValidationConfig) -> list[dict[str, Any]]:
        tasks = dataset
        if config.task_ids:
            wanted = set(config.task_ids)
            tasks = [item for item in dataset if int(item.get("task_id")) in wanted]
            found = {int(item.get("task_id")) for item in tasks}
            missing = sorted(wanted - found)
            if missing:
                raise ValueError(f"Unknown MBPP task ids: {missing}")

        tasks = list(tasks)
        if config.shuffle:
            random.Random(config.random_seed).shuffle(tasks)
        if config.sample_size is not None:
            if config.sample_size <= 0:
                raise ValueError("sample_size must be positive")
            tasks = tasks[: config.sample_size]
        if not tasks:
            raise ValueError("MBPP task selection produced no tasks")
        return tasks

    def _evaluate_task(
        self,
        llm: HumanEvalOpenAICompatibleModel,
        task: dict[str, Any],
    ) -> dict[str, Any]:
        prompt = self._prompt_for_task(task)
        generated_code = llm._chat(
            prompt=prompt,
            n=1,
            temperature=llm.temperature,
        )[0]
        sanitized_code = self._strip_markdown_fences(generated_code)
        passed, error_message = self._run_task_tests(task, sanitized_code)
        return {
            "task_id": int(task["task_id"]),
            "prompt": task.get("prompt"),
            "passed": passed,
            "error": error_message,
            "generated_code": sanitized_code,
            "test_list": list(task.get("test_list") or []),
            "test_imports": list(task.get("test_imports") or []),
        }

    def _run_task_tests(self, task: dict[str, Any], generated_code: str) -> tuple[bool, str | None]:
        namespace: dict[str, Any] = {"__builtins__": __builtins__}
        try:
            exec(generated_code, namespace, namespace)
            for import_stmt in task.get("test_imports") or []:
                exec(import_stmt, namespace, namespace)
            for test_stmt in task.get("test_list") or []:
                exec(test_stmt, namespace, namespace)
        except Exception as exc:
            return False, str(exc)
        return True, None

    def _prompt_for_task(self, task: dict[str, Any]) -> str:
        return (
            "Solve the following Python programming task.\n\n"
            f"Task:\n{task.get('prompt', '').strip()}\n\n"
            "Return only Python code. Do not include markdown fences or explanations."
        )

    def _strip_markdown_fences(self, text: str) -> str:
        stripped = text.strip()
        if stripped.startswith("```"):
            lines = stripped.splitlines()
            if lines:
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            return "\n".join(lines).strip()
        return stripped

    def _status_for_score(self, score: float | None, pass_threshold: float | None) -> str:
        if score is None:
            return "skipped"
        if pass_threshold is None:
            return "passed"
        return "passed" if score >= pass_threshold else "failed"

    def _resolve_output_dir(self, output_dir: str | Path) -> Path:
        path = Path(output_dir)
        return path if path.is_absolute() else self.workspace_root / path

    def _dataset_path(self, config: MBPPValidationConfig) -> Path:
        if config.dataset_path is not None:
            path = Path(config.dataset_path)
            return path if path.is_absolute() else self.workspace_root / path
        return self.workspace_root / ".mas" / "datasets" / "mbpp" / "sanitized-mbpp.json"

    def _materialized_dataset_path(self, output_dir: Path, config: MBPPValidationConfig) -> Path:
        dataset_path = self._dataset_path(config)
        if dataset_path.exists():
            return dataset_path
        return output_dir / "sanitized-mbpp.json"

    def _required_runtime(self, key: str) -> Any:
        value = self.runtime.get(key)
        if value:
            return value
        raise RuntimeError(f"MBPP requires runtime setting '{key}'")

    def _result(self, *, stage: str, score: float | None, status: str, details: dict[str, Any]) -> dict[str, Any]:
        return {
            "stage": stage,
            "metric": "mbpp",
            "score": score,
            "status": status,
            "details": details,
        }
