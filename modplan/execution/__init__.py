"""The shared execution package (section 2 of ``docs/execution-model.md``): the reader of the execution model, and what the
validator asks of its Expressions (`arithmetic`). It reads AAS JSON (the form a server or a file gives), not the pydantic templates, and
depends on aas-model only for its constants; the lab vocabulary is read from the ontologies beside it.

    reading = read(environment)            # environment: the dict of an AAS JSON file
    reading.capabilities, reading.goal, reading.knowledge, reading.findings
    reading.to_canonical()                 # section 15, as JSON
"""

from modplan.execution.arithmetic import degree, piecewise
from modplan.execution.model import (
    And, Apply, Capability, CapabilityProperty, Condition, Constraint, Derivation, Dynamics, Effect, Element, Exists, Finding,
    FixedSubject, ForAll, FormulaOperand, Goal, Knowledge, Literal, MetricValue, Metric, ModelReference, Not, OneOf, Or,
    Outcome, Parameter, Pi, Preference, Reading, RequirementSubject, RuntimeSubject, State, SubjectRef, Translation, Variable,
    VariableRef, Violations, When, compact,
)
from modplan.execution.read import read
from modplan.execution.vocabulary import Vocabulary, VocabularyProperty

__all__ = [
    "And", "Apply", "Capability", "CapabilityProperty", "Condition", "Constraint", "Derivation", "Dynamics", "Effect", "Element",
    "Exists", "Finding", "FixedSubject", "ForAll", "FormulaOperand", "Goal", "Knowledge", "Literal",
    "Metric", "MetricValue", "ModelReference", "Not", "OneOf", "Or", "Outcome", "Parameter", "Pi", "Preference", "Reading",
    "RequirementSubject", "RuntimeSubject", "State", "SubjectRef", "Translation", "Variable", "VariableRef", "Violations",
    "Vocabulary", "VocabularyProperty", "When", "compact", "degree", "piecewise", "read",
]
