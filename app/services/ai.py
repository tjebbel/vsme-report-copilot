"""The AI agent service: streamed disclosure drafts, and a data review agent with tools."""
from __future__ import annotations

import ast
import json
import operator
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from .. import vsme
from ..llm import LLM, Message, Tool
from ..numbers import unverified_numbers
from ..telemetry import Recorder, TracedLLM

LANGUAGES = {"en": "English", "nl": "Dutch (Nederlands)"}

DRAFT_SYSTEM = """You write one section of a company's sustainability report under the Basic Module of the EU Voluntary Standard for sustainability reporting (VSME).

Rules:
- Use only the data given. Never invent numbers, targets, policies, certifications or events.
- Mention each value with its unit, as given. Do no arithmetic: derived values are already calculated.
- Write plain, factual business prose in one to three short paragraphs, without headings or marketing language, in the language the request asks for.
- If required data is missing, write what you can and end with one line: "Missing: <items>"."""

REVIEW_SYSTEM = """You review a company's sustainability data for the Basic Module of the EU Voluntary Standard (VSME, disclosures B1 to B11) before its report is written.

Read the data with get_disclosure. Look for missing required data, numbers that do not add up (use calculate), values in the wrong unit and implausible values. Call flag_issue once for every real problem, with practical advice. Do not flag things that are fine. Finish with a two-sentence summary for the company."""


@dataclass
class DraftRequest:
    company: str
    sector: str
    country: str
    year: int
    code: str
    lines: list[str]
    derived: list[str]
    missing: list[str]
    language: str = "en"

    def prompt(self) -> str:
        disclosure = vsme.get(self.code)
        parts = [
            f"Company: {self.company} ({self.sector or 'sector not given'}, {self.country}). Reporting year: {self.year}.",
            f"Section: {disclosure.code} {disclosure.title}. {disclosure.summary}",
            "Data:",
            *(f"- {line}" for line in self.lines or ["(no data entered)"]),
        ]
        if self.derived:
            parts += ["Derived values:", *(f"- {line}" for line in self.derived)]
        if self.missing:
            parts.append(f"Required but missing: {', '.join(self.missing)}")
        parts.append(f"Write the section in {LANGUAGES.get(self.language, 'English')}." + (
            ' Keep numbers exactly as given and use "Ontbreekt:" for the missing line.' if self.language == "nl" else ""))
        return "\n".join(parts)

    def evidence(self) -> list[str]:
        return [self.prompt()]


@dataclass
class ReviewIssue:
    disclosure: str
    severity: str
    message: str


@dataclass
class ReviewResult:
    issues: list[ReviewIssue] = field(default_factory=list)
    summary: str = ""
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


REVIEW_TOOLS = [
    Tool("get_disclosure", "Read the entered data, derived values and missing required fields of one disclosure (B1-B11).",
         {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}),
    Tool("calculate", "Evaluate arithmetic, e.g. 12 + 7 or 30 / 1.2.",
         {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}),
    Tool("flag_issue", "Report one problem in the data.",
         {"type": "object", "properties": {
             "code": {"type": "string", "description": "Disclosure, e.g. B8"},
             "severity": {"type": "string", "enum": ["high", "medium", "low"]},
             "message": {"type": "string", "description": "What is wrong and what to do about it."}},
          "required": ["code", "severity", "message"]}),
]

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.USub: operator.neg}


def calculate(expression: str) -> float:
    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](walk(node.operand))
        raise ValueError("Only numbers and + - * / are allowed.")

    return walk(ast.parse(expression.replace(",", ""), mode="eval"))


class AIService:
    def __init__(self, llm_factory: Callable[[], LLM], recorder: Recorder | None = None):
        self._factory = llm_factory
        self._llm: LLM | None = None
        self.recorder = recorder or Recorder()

    @property
    def llm(self) -> LLM:
        if self._llm is None:
            self._llm = TracedLLM(self._factory(), self.recorder)
        return self._llm

    @property
    def model(self) -> str:
        return self.llm.model

    def stream_draft(self, request: DraftRequest) -> Iterator[str]:
        yield from self.llm.stream(DRAFT_SYSTEM, [Message("user", request.prompt())], max_tokens=900)

    @staticmethod
    def check_numbers(text: str, request: DraftRequest) -> list[str]:
        return unverified_numbers(text, request.evidence())

    def review(self, read_disclosure: Callable[[str], str], max_steps: int = 12) -> ReviewResult:
        result = ReviewResult()
        messages = [Message("user", "Review the data of all disclosures B1 to B11.")]
        for _ in range(max_steps):
            response = self.llm.chat(REVIEW_SYSTEM, messages, REVIEW_TOOLS, max_tokens=1500)
            result.input_tokens += response.input_tokens
            result.output_tokens += response.output_tokens
            if not response.tool_calls:
                result.summary = response.text.strip()
                return result
            messages.append(Message("assistant", response.text, response.tool_calls))
            for call in response.tool_calls:
                args = call.arguments
                try:
                    if call.name == "get_disclosure":
                        output = read_disclosure(str(args["code"]))
                    elif call.name == "calculate":
                        output = f"{args['expression']} = {calculate(str(args['expression'])):.6g}"
                    elif call.name == "flag_issue":
                        result.issues.append(ReviewIssue(str(args["code"]).upper(), str(args.get("severity", "medium")), str(args["message"])))
                        output = "Recorded."
                    else:
                        output = f"Unknown tool {call.name}."
                except Exception as exc:
                    output = f"Error: {exc}"
                messages.append(Message("tool", output, tool_call_id=call.id, name=call.name))
        result.summary = "The review stopped after the maximum number of steps."
        return result


def describe_for_review(code: str, lines: list[str], derived: list[str], gaps: list[str]) -> str:
    disclosure = vsme.get(code)
    return json.dumps({"disclosure": f"{disclosure.code} {disclosure.title}", "data": lines, "derived": derived, "missing_required": gaps})
