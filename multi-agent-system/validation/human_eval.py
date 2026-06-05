from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib import error, request


@dataclass
class HumanEvalValidationConfig:
    enabled: bool = True
    tasks: list[str] = field(default_factory=list)
    n: int = 10
    k: int = 1
    verbose_mode: bool = False
    pass_threshold: float | None = None
    output_dir: str | Path = ".mas/human_eval"
    model: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None

    @classmethod
    def model_validate(cls, value: Any) -> "HumanEvalValidationConfig":
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if not isinstance(value, dict):
            raise TypeError("HumanEval validation config must be a dict")
        return cls(**value)


class HumanEvalOpenAICompatibleModel:
    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int | None = None,
    ) -> None:
        from deepeval.models import DeepEvalBaseLLM

        class _Adapter(DeepEvalBaseLLM):
            def __init__(self, outer: "HumanEvalOpenAICompatibleModel") -> None:
                self._outer = outer
                super().__init__(model=outer.model_name)

            def load_model(self, *args: Any, **kwargs: Any) -> None:
                return None

            def generate(self, prompt: str, *args: Any, **kwargs: Any) -> str:
                return self._outer._chat(prompt=prompt, n=1, temperature=self._outer.temperature)[0]

            async def a_generate(self, prompt: str, *args: Any, **kwargs: Any) -> str:
                return self.generate(prompt, *args, **kwargs)

            def get_model_name(self, *args: Any, **kwargs: Any) -> str:
                return self._outer.model_name

            def generate_samples(self, prompt: str, n: int, temperature: float) -> list[str]:
                return self._outer._chat(prompt=prompt, n=n, temperature=temperature)

        self.model_name = model
        self.api_key = api_key
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.adapter = _Adapter(self)

    def _chat(self, *, prompt: str, n: int, temperature: float) -> list[str]:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": [{"role": "user", "content": prompt}],
            "n": n,
            "temperature": temperature,
        }
        if self.max_output_tokens is not None:
            payload["max_tokens"] = self.max_output_tokens

        req = request.Request(
            url=f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=120) as response:
                body = json.loads(response.read().decode("utf-8"))
        except error.HTTPError as exc:
            response_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"HumanEval LLM request failed with status {exc.code}: {response_body}"
            ) from exc
        except error.URLError as exc:
            raise RuntimeError(f"HumanEval LLM request failed: {exc.reason}") from exc

        choices = body.get("choices") or []
        completions = [
            ((choice.get("message") or {}).get("content") or "").strip()
            for choice in choices
        ]
        if not completions:
            raise RuntimeError("HumanEval LLM request returned no completions")
        return completions


class HumanEvalValidator:
    def __init__(self, workspace_root: Path, runtime: dict[str, Any] | None = None) -> None:
        self.workspace_root = workspace_root
        self.runtime = runtime or {}

    def validate_stage(self, stage: Any, config: HumanEvalValidationConfig | None = None) -> dict[str, Any]:
        config = config or HumanEvalValidationConfig()
        output_dir = self._resolve_output_dir(config.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        if not config.enabled:
            return {
                "stage": stage.role.value,
                "metric": "human_eval",
                "score": None,
                "status": "skipped",
                "details": {"reason": "HumanEval validation is disabled"},
            }

        try:
            from deepeval.benchmarks import HumanEval
            from deepeval.benchmarks.tasks import HumanEvalTask
        except Exception as exc:
            return {
                "stage": stage.role.value,
                "metric": "human_eval",
                "score": None,
                "status": "error",
                "details": {
                    "error": str(exc),
                    "reason": "deepeval is not installed; add the dependency before running HumanEval",
                },
            }

        try:
            tasks = self._resolve_tasks(config.tasks, HumanEvalTask)
            llm = HumanEvalOpenAICompatibleModel(
                model=config.model or self._required_runtime("model"),
                api_key=config.api_key or self._required_runtime("api_key"),
                base_url=config.base_url or self.runtime.get("base_url"),
                temperature=config.temperature
                if config.temperature is not None
                else float(self.runtime.get("temperature", 0.0) or 0.0),
                max_output_tokens=config.max_output_tokens
                or self.runtime.get("max_output_tokens"),
            ).adapter
            benchmark = HumanEval(
                tasks=tasks,
                n=config.n,
                verbose_mode=config.verbose_mode,
            )
            result = benchmark.evaluate(model=llm, k=config.k)
            predictions_path, task_scores_path = self._write_outputs(
                benchmark=benchmark,
                output_dir=output_dir,
            )
            score = result.overall_accuracy
            status = self._status_for_score(score, config.pass_threshold)
            return {
                "stage": stage.role.value,
                "metric": "human_eval",
                "score": score,
                "status": status,
                "details": {
                    "tasks": [task.value for task in tasks],
                    "tasks_count": len(tasks),
                    "n": config.n,
                    "k": config.k,
                    "pass_threshold": config.pass_threshold,
                    "predictions_path": str(predictions_path) if predictions_path else None,
                    "task_scores_path": str(task_scores_path) if task_scores_path else None,
                },
            }
        except Exception as exc:
            return {
                "stage": stage.role.value,
                "metric": "human_eval",
                "score": None,
                "status": "error",
                "details": {
                    "error": str(exc),
                    "config": asdict(config),
                },
            }

    def _resolve_output_dir(self, output_dir: str | Path) -> Path:
        path = Path(output_dir)
        return path if path.is_absolute() else self.workspace_root / path

    def _required_runtime(self, key: str) -> Any:
        value = self.runtime.get(key)
        if value:
            return value
        raise RuntimeError(f"HumanEval requires runtime setting '{key}'")

    def _resolve_tasks(self, task_values: list[str], task_enum: Any) -> list[Any]:
        if not task_values:
            return list(task_enum)

        resolved = []
        available_by_name = {item.name.lower(): item for item in task_enum}
        available_by_value = {item.value.lower(): item for item in task_enum}
        for raw_value in task_values:
            key = raw_value.strip().lower()
            task = available_by_name.get(key) or available_by_value.get(key)
            if task is None:
                raise ValueError(f"Unknown HumanEval task '{raw_value}'")
            resolved.append(task)
        return resolved

    def _status_for_score(self, score: float, pass_threshold: float | None) -> str:
        if pass_threshold is None:
            return "passed"
        return "passed" if score >= pass_threshold else "failed"

    def _write_outputs(self, *, benchmark: Any, output_dir: Path) -> tuple[Path | None, Path | None]:
        predictions_path: Path | None = None
        task_scores_path: Path | None = None
        predictions = getattr(benchmark, "predictions", None)
        if predictions is not None:
            predictions_path = output_dir / "predictions.csv"
            predictions.to_csv(predictions_path, index=False)
        task_scores = getattr(benchmark, "task_scores", None)
        if task_scores is not None:
            task_scores_path = output_dir / "task_scores.csv"
            task_scores.to_csv(task_scores_path, index=False)
        if predictions is None and task_scores is None:
            raw_path = output_dir / "result.json"
            raw_path.write_text(
                json.dumps({"overall_score": getattr(benchmark, "overall_score", None)}, indent=2),
                encoding="utf-8",
            )
        return predictions_path, task_scores_path
