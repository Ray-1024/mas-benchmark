from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from tools import parse_json_object

if TYPE_CHECKING:
    from pipeline.runner import OpenHandsRunnerConfig


class PlanPhase(BaseModel):
    title: str = Field(min_length=5, max_length=160)
    duration: str = Field(min_length=3, max_length=80)
    tasks: list[str] = Field(min_length=1, max_length=20)
    deliverables: list[str] = Field(min_length=1, max_length=10)

    @field_validator("title", "duration")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Text fields cannot be empty.")
        return normalized

    @field_validator("tasks", "deliverables")
    @classmethod
    def validate_list_items(cls, value: list[str]) -> list[str]:
        normalized_items = [" ".join(item.split()) for item in value]
        for item in normalized_items:
            if len(item) < 6:
                raise ValueError("Plan items must contain meaningful detail.")
        return normalized_items


class TimelineEntry(BaseModel):
    phase_title: str = Field(min_length=5, max_length=160)
    duration: str = Field(min_length=3, max_length=80)
    cumulative_window: str = Field(min_length=3, max_length=80)

    @field_validator("phase_title", "duration", "cumulative_window")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Timeline fields cannot be empty.")
        return normalized


class RiskItem(BaseModel):
    risk: str = Field(min_length=10, max_length=240)
    probability: str = Field(min_length=2, max_length=40)
    impact: str = Field(min_length=2, max_length=40)
    mitigation: str = Field(min_length=10, max_length=320)

    @field_validator("risk", "probability", "impact", "mitigation")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Risk fields cannot be empty.")
        return normalized


class StructuredImplementationPlan(BaseModel):
    project_title: str = Field(min_length=5, max_length=200)
    project_summary: str = Field(min_length=20, max_length=1200)
    phases: list[PlanPhase] = Field(min_length=1, max_length=20)
    timeline_summary: list[TimelineEntry] = Field(min_length=1, max_length=20)
    total_estimated_time: str = Field(min_length=3, max_length=80)
    resource_requirements: list[str] = Field(min_length=1, max_length=15)
    recommended_tools: list[str] = Field(default_factory=list, max_length=15)
    third_party_services: list[str] = Field(default_factory=list, max_length=15)
    risks: list[RiskItem] = Field(default_factory=list, max_length=15)
    success_criteria: list[str] = Field(min_length=1, max_length=15)
    next_steps: list[str] = Field(default_factory=list, max_length=15)

    @field_validator("project_title", "project_summary", "total_estimated_time")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Summary fields cannot be empty.")
        return normalized

    @field_validator(
        "resource_requirements",
        "recommended_tools",
        "third_party_services",
        "success_criteria",
        "next_steps",
    )
    @classmethod
    def validate_string_list(cls, value: list[str]) -> list[str]:
        normalized_items = [" ".join(item.split()) for item in value]
        for item in normalized_items:
            if len(item) < 4:
                raise ValueError("List items must contain meaningful detail.")
        return normalized_items

    @model_validator(mode="after")
    def validate_consistency(self) -> "StructuredImplementationPlan":
        phase_titles = [phase.title.casefold() for phase in self.phases]
        if len(phase_titles) != len(set(phase_titles)):
            raise ValueError("Phase titles must be unique.")

        timeline_titles = {entry.phase_title.casefold() for entry in self.timeline_summary}
        missing = [phase.title for phase in self.phases if phase.title.casefold() not in timeline_titles]
        if missing:
            raise ValueError(
                "Timeline summary must include every phase title: " + ", ".join(missing)
            )
        return self

    def to_markdown(self) -> str:
        lines = [
            f"## Implementation Plan: {self.project_title}",
            "",
            self.project_summary,
            "",
        ]
        for index, phase in enumerate(self.phases, start=1):
            lines.append(f"### Phase {index}: {phase.title}")
            lines.append("")
            lines.append(f"**Duration**: {phase.duration}")
            lines.append("")
            lines.append("**Tasks**:")
            lines.extend(f"- {task}" for task in phase.tasks)
            lines.append("")
            lines.append("**Deliverables**:")
            lines.extend(f"- {item}" for item in phase.deliverables)
            lines.append("")
            lines.append("---")
            lines.append("")

        lines.extend(["## Timeline Summary", ""])
        lines.append("| Phase | Duration | Cumulative Window |")
        lines.append("|-------|----------|-------------------|")
        for entry in self.timeline_summary:
            lines.append(
                f"| {entry.phase_title} | {entry.duration} | {entry.cumulative_window} |"
            )
        lines.extend(["", f"**Total Estimated Time**: {self.total_estimated_time}", "", "## Resource Requirements", ""])
        lines.extend(f"- {item}" for item in self.resource_requirements)
        if self.recommended_tools:
            lines.extend(["", "## Recommended Tools", ""])
            lines.extend(f"- {item}" for item in self.recommended_tools)
        if self.third_party_services:
            lines.extend(["", "## Third-Party Services", ""])
            lines.extend(f"- {item}" for item in self.third_party_services)
        if self.risks:
            lines.extend(["", "## Risk Mitigation", ""])
            lines.append("| Risk | Probability | Impact | Mitigation |")
            lines.append("|------|-------------|--------|------------|")
            for item in self.risks:
                lines.append(
                    f"| {item.risk} | {item.probability} | {item.impact} | {item.mitigation} |"
                )
        lines.extend(["", "## Success Criteria", ""])
        lines.extend(f"- {item}" for item in self.success_criteria)
        if self.next_steps:
            lines.extend(["", "## Next Steps", ""])
            for index, item in enumerate(self.next_steps, start=1):
                lines.append(f"{index}. {item}")
        return "\n".join(lines).strip() + "\n"

    @classmethod
    def from_json_file(cls, path: str | Path) -> "StructuredImplementationPlan":
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))

    def save_json(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        return target


class ImplementationPlanGenerationError(RuntimeError):
    pass


class ImplementationPlanGenerator:
    def __init__(
        self,
        config: OpenHandsRunnerConfig,
        system_prompt: str | None = None,
    ) -> None:
        self.config = config
        self.system_prompt = system_prompt or (
            "You generate software implementation plans. "
            "Return strict JSON only, and ensure the response matches the provided schema exactly."
        )

    def generate_implementation_plan(self, prompt: str) -> StructuredImplementationPlan:
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("Prompt must not be empty.")

        response_text = self._call_llm(
            [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": self._user_prompt(prompt)},
            ]
        )
        try:
            payload = parse_json_object(response_text)
        except ValueError as exc:
            raise ImplementationPlanGenerationError("LLM response was not valid JSON.") from exc

        try:
            return StructuredImplementationPlan.model_validate(payload)
        except ValidationError as exc:
            raise ImplementationPlanGenerationError(
                "LLM response did not match the implementation plan schema."
            ) from exc

    def generate_implementation_plan_markdown(self, prompt: str) -> str:
        return self.generate_implementation_plan(prompt).to_markdown()

    def generate_implementation_plan_to_json(
        self,
        prompt: str,
        path: str | Path,
    ) -> StructuredImplementationPlan:
        plan = self.generate_implementation_plan(prompt)
        plan.save_json(path)
        return plan

    def load_implementation_plan_from_json(self, path: str | Path) -> StructuredImplementationPlan:
        return StructuredImplementationPlan.from_json_file(path)

    def _user_prompt(self, prompt: str) -> str:
        schema = json.dumps(
            StructuredImplementationPlan.model_json_schema(),
            ensure_ascii=False,
            indent=2,
        )
        return (
            "Create a structured software implementation plan from the prompt below.\n"
            "The output must be JSON only and conform to the schema.\n"
            "Provide phased execution, timeline coverage for every phase, resource needs,\n"
            "risks, success criteria, and practical next steps.\n"
            "Keep the plan specific, implementation-oriented, and realistic.\n\n"
            f"Schema:\n```json\n{schema}\n```\n\n"
            f"Prompt:\n{prompt}\n"
        )

    def _call_llm(self, messages: list[dict[str, str]]) -> str:
        llm = self._create_llm()
        for method_name in ("completion", "chat_completion"):
            method = getattr(llm, method_name, None)
            if method is None:
                continue
            response = method(messages=messages)
            return self._response_text(response)

        invoke = getattr(llm, "invoke", None)
        if invoke is not None:
            return self._response_text(invoke(messages))

        if callable(llm):
            return self._response_text(llm(messages))

        raise RuntimeError("Unsupported OpenHands LLM interface")

    def _create_llm(self) -> Any:
        from openhands.sdk import LLM

        return LLM(
            model=self.config.model,
            base_url=self.config.base_url,
            api_key=self.config.api_key,
            temperature=self.config.temperature,
            max_output_tokens=self.config.max_output_tokens,
        )

    def _response_text(self, response: Any) -> str:
        if isinstance(response, str):
            return response
        if isinstance(response, dict):
            return self._response_text_from_dict(response)

        content = getattr(response, "content", None)
        if content is not None:
            return str(content)

        choices = getattr(response, "choices", None)
        if choices:
            return self._response_text_from_choice(choices[0])

        return str(response)

    def _response_text_from_dict(self, response: dict[str, Any]) -> str:
        if "content" in response:
            return str(response["content"])
        choices = response.get("choices")
        if choices:
            return self._response_text_from_choice(choices[0])
        return json.dumps(response, ensure_ascii=False)

    def _response_text_from_choice(self, choice: Any) -> str:
        if isinstance(choice, dict):
            message = choice.get("message")
            if isinstance(message, dict) and "content" in message:
                return str(message["content"])
            if "text" in choice:
                return str(choice["text"])

        message = getattr(choice, "message", None)
        if message is not None:
            content = getattr(message, "content", None)
            if content is not None:
                return str(content)

        text = getattr(choice, "text", None)
        if text is not None:
            return str(text)
        return str(choice)
