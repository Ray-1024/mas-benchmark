from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from tools import parse_json_object

if TYPE_CHECKING:
    from pipeline.runner import OpenHandsRunnerConfig


class ArchitectureSection(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    bullets: list[str] = Field(min_length=1, max_length=12)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if len(normalized) < 3:
            raise ValueError("Section title must be descriptive.")
        return normalized

    @field_validator("bullets")
    @classmethod
    def validate_bullets(cls, value: list[str]) -> list[str]:
        normalized_items = [" ".join(item.split()) for item in value]
        for item in normalized_items:
            if len(item) < 10:
                raise ValueError("Each bullet must contain meaningful detail.")
        return normalized_items


class DataEntity(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    fields: list[str] = Field(min_length=1, max_length=20)
    responsibilities: list[str] = Field(min_length=1, max_length=8)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if len(normalized) < 2:
            raise ValueError("Entity name must be descriptive.")
        return normalized

    @field_validator("fields", "responsibilities")
    @classmethod
    def validate_string_list(cls, value: list[str]) -> list[str]:
        normalized_items = [" ".join(item.split()) for item in value]
        for item in normalized_items:
            if len(item) < 2:
                raise ValueError("List values cannot be empty.")
        return normalized_items


class StructuredArchitecture(BaseModel):
    project_summary: str = Field(min_length=20, max_length=1200)
    architecture_pattern: str = Field(min_length=10, max_length=240)
    system_overview: list[str] = Field(min_length=3, max_length=12)
    components: list[ArchitectureSection] = Field(min_length=2, max_length=12)
    data_entities: list[DataEntity] = Field(min_length=1, max_length=20)
    security: list[str] = Field(min_length=1, max_length=10)
    deployment: list[str] = Field(min_length=1, max_length=10)
    integrations: list[str] = Field(default_factory=list, max_length=10)
    operational_considerations: list[str] = Field(min_length=1, max_length=12)

    @field_validator(
        "project_summary",
        "architecture_pattern",
        mode="before",
    )
    @classmethod
    def normalize_string(cls, value: Any) -> Any:
        if isinstance(value, str):
            return " ".join(value.split())
        return value

    @field_validator(
        "system_overview",
        "security",
        "deployment",
        "integrations",
        "operational_considerations",
    )
    @classmethod
    def validate_detail_list(cls, value: list[str]) -> list[str]:
        normalized_items = [" ".join(item.split()) for item in value]
        for item in normalized_items:
            if len(item) < 8:
                raise ValueError("Architecture details must be meaningful.")
        return normalized_items

    @model_validator(mode="after")
    def validate_component_titles(self) -> "StructuredArchitecture":
        titles = [section.title.casefold() for section in self.components]
        if len(titles) != len(set(titles)):
            raise ValueError("Component section titles must be unique.")
        entity_names = [entity.name.casefold() for entity in self.data_entities]
        if len(entity_names) != len(set(entity_names)):
            raise ValueError("Data entity names must be unique.")
        return self

    def to_markdown(self) -> str:
        lines = [
            "## System Architecture Overview",
            "",
            f"**Project Summary**: {self.project_summary}",
            "",
            "### Architecture Pattern",
            f"**{self.architecture_pattern}**",
            "",
            "### High-Level System Overview",
        ]
        lines.extend(f"- {item}" for item in self.system_overview)
        lines.extend(["", "## Component Architecture", ""])
        for index, section in enumerate(self.components, start=1):
            lines.append(f"### {index}. {section.title}")
            lines.extend(f"- {bullet}" for bullet in section.bullets)
            lines.append("")

        lines.extend(["## Data Architecture", ""])
        for entity in self.data_entities:
            lines.append(f"### {entity.name}")
            lines.append(f"- **Fields**: {', '.join(entity.fields)}")
            lines.append(f"- **Responsibilities**: {', '.join(entity.responsibilities)}")
            lines.append("")

        lines.extend(["## Security Architecture", ""])
        lines.extend(f"- {item}" for item in self.security)
        lines.extend(["", "## Deployment Architecture", ""])
        lines.extend(f"- {item}" for item in self.deployment)
        if self.integrations:
            lines.extend(["", "## Integration Architecture", ""])
            lines.extend(f"- {item}" for item in self.integrations)
        lines.extend(["", "## Operational Considerations", ""])
        lines.extend(f"- {item}" for item in self.operational_considerations)
        return "\n".join(lines).strip() + "\n"

    @classmethod
    def from_json_file(cls, path: str | Path) -> "StructuredArchitecture":
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))

    def save_json(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        return target


class ArchitectureGenerationError(RuntimeError):
    pass


class ArchitectureGenerator:
    def __init__(
        self,
        config: OpenHandsRunnerConfig,
        system_prompt: str | None = None,
    ) -> None:
        self.config = config
        self.system_prompt = system_prompt or (
            "You generate software architecture documents. "
            "Return strict JSON only, and ensure the response matches the provided schema exactly."
        )

    def generate_architecture(self, prompt: str) -> StructuredArchitecture:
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
            raise ArchitectureGenerationError("LLM response was not valid JSON.") from exc

        try:
            return StructuredArchitecture.model_validate(payload)
        except ValidationError as exc:
            raise ArchitectureGenerationError(
                "LLM response did not match the architecture schema."
            ) from exc

    def generate_architecture_markdown(self, prompt: str) -> str:
        return self.generate_architecture(prompt).to_markdown()

    def generate_architecture_to_json(self, prompt: str, path: str | Path) -> StructuredArchitecture:
        architecture = self.generate_architecture(prompt)
        architecture.save_json(path)
        return architecture

    def load_architecture_from_json(self, path: str | Path) -> StructuredArchitecture:
        return StructuredArchitecture.from_json_file(path)

    def _user_prompt(self, prompt: str) -> str:
        schema = json.dumps(StructuredArchitecture.model_json_schema(), ensure_ascii=False, indent=2)
        return (
            "Create a structured software architecture description from the prompt below.\n"
            "The output must be JSON only and conform to the schema.\n"
            "Provide a practical architecture pattern, high-level system overview, component breakdown,\n"
            "core data entities, security guidance, deployment notes, optional integrations, and operations details.\n"
            "Keep the design implementation-oriented and specific to the prompt.\n\n"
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
