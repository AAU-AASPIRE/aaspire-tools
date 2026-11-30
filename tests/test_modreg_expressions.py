"""The Expression modreg writes from the text of a module specification (``modreg.expressions``): the tree of aas-model's authoring helper,
with the formula as the root's display name."""

from __future__ import annotations

import re

import pytest

from aas_model.constants import OM_MAX, OM_PLUS, OM_TIMES
from aas_model.submodel_templates.execution import ExprReference, Expression
from aas_pydantic import Key, ModelReference

from modreg.expressions import expression

REFS = {name: ModelReference(key=(Key(type_="Submodel", value=name),)) for name in ("a", "b", "c")}
BIND = lambda name: ExprReference(value=REFS[name])                          # noqa: E731


@pytest.mark.parametrize("text", [
    "a + b + c", "a - b - c", "a * b * c", "a + (b + c)", "a / (b * c) - 2.5", "-a * 3", "max(2, a / b, 0.5)", "min(a, b) + c",
    "1000 * a / (pi * b * b / 4)", "1e-3 * a",
])
def test_the_tree_is_that_of_the_authoring_helper_of_aas_model(text):
    names = {name: REFS[name] for name in REFS if re.search(rf"\b{name}\b", text)}
    written = expression(text, BIND)
    assert written.model_dump() == Expression.from_text(text, names).model_dump()


def test_a_chain_is_one_nary_node_and_a_bracketed_group_a_node_of_its_own():
    flat = expression("a + b + c", BIND).term["Term_00"]
    assert flat.supplemental_semantic_ids == [OM_PLUS] and len(flat.term) == 3
    grouped = expression("a + (b + c)", BIND).term["Term_00"]
    assert len(grouped.term) == 2 and grouped.term["Term_01"].supplemental_semantic_ids == [OM_PLUS]
    assert expression("max(2, a)", BIND).term["Term_00"].supplemental_semantic_ids == [OM_MAX]
    assert expression("a * b", BIND).term["Term_00"].supplemental_semantic_ids == [OM_TIMES]


def test_the_display_name_states_the_formula_and_a_text_that_is_no_formula_is_refused():
    assert expression("a / b + 1", BIND).display_name == {"en": "a / b + 1"}
    with pytest.raises(ValueError):
        expression("a +", BIND)
