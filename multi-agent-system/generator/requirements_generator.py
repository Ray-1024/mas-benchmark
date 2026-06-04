from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, ValidationError, field_validator, model_validator

from tools import parse_json_object

if TYPE_CHECKING:
    from pipeline.runner import OpenHandsRunnerConfig


RequirementKind = Literal["functional", "non_functional"]
RequirementId = Annotated[str, StringConstraints(pattern=r"^(FR|NFR)-\d{2}$", strip_whitespace=True)]


class RequirementItem(BaseModel):
    requirement_id: RequirementId
    kind: RequirementKind
    statement: str = Field(min_length=10, max_length=500)

    @field_validator("statement")
    @classmethod
    def validate_statement(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if normalized.endswith((".", "!", "?")):
            normalized = normalized[:-1].rstrip()
        if len(normalized) < 10:
            raise ValueError("Requirement statement must be descriptive.")
        return normalized

    @model_validator(mode="after")
    def validate_id_prefix(self) -> "RequirementItem":
        expected_prefix = "FR" if self.kind == "functional" else "NFR"
        if not self.requirement_id.startswith(f"{expected_prefix}-"):
            raise ValueError(
                f"Requirement id '{self.requirement_id}' must match kind '{self.kind}'."
            )
        return self


class RequirementGroup(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    items: list[RequirementItem] = Field(min_length=1)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Group name cannot be empty.")
        return normalized


class StructuredRequirements(BaseModel):
    project_summary: str = Field(min_length=20, max_length=1200)
    functional_requirements: list[RequirementGroup] = Field(min_length=1)
    non_functional_requirements: list[RequirementGroup] = Field(min_length=1)

    @field_validator("project_summary")
    @classmethod
    def validate_project_summary(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if len(normalized) < 20:
            raise ValueError("Project summary must contain meaningful context.")
        return normalized

    @model_validator(mode="after")
    def validate_groups(self) -> "StructuredRequirements":
        seen_ids: set[str] = set()
        for expected_kind, groups in (
            ("functional", self.functional_requirements),
            ("non_functional", self.non_functional_requirements),
        ):
            for group in groups:
                for item in group.items:
                    if item.kind != expected_kind:
                        raise ValueError(
                            f"Requirement '{item.requirement_id}' is in the wrong section."
                        )
                    if item.requirement_id in seen_ids:
                        raise ValueError(f"Duplicate requirement id: {item.requirement_id}")
                    seen_ids.add(item.requirement_id)
        return self

    def to_markdown(self) -> str:
        lines = [
            "## Project Summary",
            "",
            self.project_summary,
            "",
            "## Functional Requirements",
            "",
        ]
        lines.extend(self._groups_to_markdown(self.functional_requirements))
        lines.extend(["", "## Non-Functional Requirements", ""])
        lines.extend(self._groups_to_markdown(self.non_functional_requirements))
        return "\n".join(lines).strip() + "\n"

    @classmethod
    def from_json_file(cls, path: str | Path) -> "StructuredRequirements":
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))

    def save_json(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        return target

    def _groups_to_markdown(self, groups: list[RequirementGroup]) -> list[str]:
        lines: list[str] = []
        for index, group in enumerate(groups):
            if index:
                lines.append("")
            lines.append(f"### {group.name}")
            for item in group.items:
                lines.append(f"- **{item.requirement_id}**: {item.statement}")
        return lines


class RequirementsGenerationError(RuntimeError):
    pass


class RequirementsGenerator:
    def __init__(
        self,
        config: OpenHandsRunnerConfig,
        system_prompt: str | None = None,
    ) -> None:
        self.config = config
        self.system_prompt = system_prompt or (
            "You generate high-quality software requirements. "
            "Return strict JSON only, and ensure the response matches the provided schema exactly."
        )

    def generate_requirements(self, prompt: str) -> StructuredRequirements:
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
            raise RequirementsGenerationError("LLM response was not valid JSON.") from exc

        try:
            return StructuredRequirements.model_validate(payload)
        except ValidationError as exc:
            raise RequirementsGenerationError(
                "LLM response did not match the requirements schema."
            ) from exc

    def generate_requirements_markdown(self, prompt: str) -> str:
        return self.generate_requirements(prompt).to_markdown()

    def generate_requirements_to_json(self, prompt: str, path: str | Path) -> StructuredRequirements:
        requirements = self.generate_requirements(prompt)
        requirements.save_json(path)
        return requirements

    def load_requirements_from_json(self, path: str | Path) -> StructuredRequirements:
        return StructuredRequirements.from_json_file(path)

    def _user_prompt(self, prompt: str) -> str:
        schema = json.dumps(StructuredRequirements.model_json_schema(), ensure_ascii=False, indent=2)
        return (
            "Create structured software requirements from the prompt below.\n"
            "The output must be JSON only and conform to the schema.\n"
            "Use category groupings similar to typical requirements documents.\n"
            "Include concise but specific requirements with unique ids.\n"
            "Functional requirements must use ids FR-01, FR-02, etc.\n"
            "Non-functional requirements must use ids NFR-01, NFR-02, etc.\n\n"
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
