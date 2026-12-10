"""The shared execution package (section 2 of ``docs/execution-model.md``): the reader of the execution model, and what the
validator asks of its Expressions (`arithmetic`). It reads AAS JSON (the form a server or a file gives), not the pydantic templates, and
depends on aas-model only for its constants; the lab vocabulary is read from the ontologies beside it.

    reading = read(environment)            # environment: the dict of an AAS JSON file
    reading.capabilities, reading.goal, reading.knowledge, reading.findings
    reading.to_canonical()                 # section 15, as JSON
    graphs = read_graph(environment)       # the process graphs (section 17), their canonical reading section 17.9's
    check_bound(graph, reading)            # the graph's rules that need the leaves' bound capabilities (17.8)
    place_claims(graph, reading, holder)   # the claim scopes (17.4) placed and checked

The writer of the graph, ``modplan.execution.write.write_graph``, makes AAS elements from aas-model's classes, so it is not
imported here: reading needs no more of aas-model than its constants.
"""

from modplan.grammar import FormulaSyntaxError, aliases, arguments, degree, parse, piecewise
from modplan.execution.model import (
    And, Capability, CapabilityProperty, Condition, Constraint, Derivation, Dynamics, Effect, Element, Exists, Finding,
    FixedSubject, Fluent, ForAll, FormulaOperand, Goal, Knowledge, Literal, MetricValue, Metric, ModelReference, Not, OneOf, Or,
    Outcome, Parameter, Preference, Reading, RequirementSubject, RuntimeSubject, State, SubjectRef, Call, CallInput, Variable,
    VariableRef, Violations, When, compact, element_identity, id_short_path, path_parts, split_identity,
)
from modplan.execution.read import is_implied, read
from modplan.execution.graph import Graph, GraphReading, check_bound, read_graph
from modplan.execution.claims import ClaimPass, place_claims
from modplan.execution.kinds import kind, kinds
from modplan.execution.resolve import Unresolved, needs_plan, planned
from modplan.execution.vocabulary import Vocabulary, VocabularyProperty

__all__ = [
    "And", "Capability", "CapabilityProperty", "Condition", "Constraint", "Derivation", "Dynamics", "Effect", "Element",
    "Exists", "Finding", "FixedSubject", "Fluent", "ForAll", "FormulaOperand", "FormulaSyntaxError", "Goal", "Knowledge", "Literal",
    "Metric", "MetricValue", "ModelReference", "Not", "OneOf", "Or", "Outcome", "Parameter", "Preference", "Reading", "Unresolved", "needs_plan", "planned",
    "RequirementSubject", "RuntimeSubject", "State", "SubjectRef", "Call", "CallInput", "Variable", "VariableRef", "Violations",
    "Vocabulary", "VocabularyProperty", "When", "Graph", "GraphReading", "read_graph", "check_bound", "ClaimPass", "place_claims", "aliases", "arguments", "compact", "is_implied", "degree", "element_identity", "id_short_path", "path_parts", "split_identity", "kind", "kinds", "parse", "piecewise", "read",
]
