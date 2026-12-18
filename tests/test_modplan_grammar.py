"""The text grammar of formulas (``modplan.grammar``, section 5.5 of the execution model's authoring grammar): the tree it gives and where
a text is not a formula."""

from __future__ import annotations

import pytest

from modplan.grammar import FormulaSyntaxError, parse


def _ast(text: str, named: bool = True) -> dict:
    """The tree of an authoring text (names); `named=False` for the text of an AAS (indexes)."""
    return parse(text, named=named).to_canonical()


def n(x: float) -> dict:
    return {"number": x}


def test_an_aas_formula_names_its_arguments_by_index():
    assert _ast("$0 * 2 + $1", named=False) == {"+": [{"*": [{"argument": 0}, n(2)]}, {"argument": 1}]}
    assert _ast("max(2, $10 / $2)", named=False) == {"max": [n(2), {"/": [{"argument": 10}, {"argument": 2}]}]}
    assert _ast("2 * pi + $0", named=False) == {"+": [{"*": [n(2), {"pi": True}]}, {"argument": 0}]}


@pytest.mark.parametrize("text, position", [("Position / 2", 0), ("$ 0", 0), ("$a", 0), ("1 + x", 4)])
def test_an_aas_formula_has_no_names_and_an_index_has_digits(text, position):
    with pytest.raises(FormulaSyntaxError) as raised:
        parse(text)
    assert raised.value.position == position


def test_an_authoring_text_has_no_indexes():
    with pytest.raises(FormulaSyntaxError):
        parse("$0 + 1", named=True)


def test_multiplication_binds_tighter_than_addition_and_brackets_override():
    assert _ast("1 + 2 * 3") == {"+": [n(1), {"*": [n(2), n(3)]}]}
    assert _ast("(1 + 2) * 3") == {"*": [{"+": [n(1), n(2)]}, n(3)]}


def test_operators_of_one_level_are_left_associative():
    assert _ast("8 - 3 - 2") == {"-": [{"-": [n(8), n(3)]}, n(2)]}
    assert _ast("8 / 4 / 2") == {"/": [{"/": [n(8), n(4)]}, n(2)]}
    assert _ast("a * b / c") == {"/": [{"*": [{"alias": "a"}, {"alias": "b"}]}, {"alias": "c"}]}


def test_a_unary_minus_belongs_to_the_factor_after_it():
    assert _ast("-2 * 3") == {"*": [{"neg": n(2)}, n(3)]}
    assert _ast("2 - -3") == {"-": [n(2), {"neg": n(3)}]}
    assert _ast("--x") == {"neg": {"neg": {"alias": "x"}}}


def test_pi_is_not_a_name_but_a_name_that_begins_with_it_is():
    assert _ast("2 * pi") == {"*": [n(2), {"pi": True}]}
    assert _ast("pi2") == {"alias": "pi2"}


def test_min_and_max_take_two_or_more_arguments_and_list_every_one():
    assert _ast("max(2, a / b)") == {"max": [n(2), {"/": [{"alias": "a"}, {"alias": "b"}]}]}
    assert _ast("max(2, a / b, 0.5)") == {"max": [n(2), {"/": [{"alias": "a"}, {"alias": "b"}]}, n(0.5)]}
    assert _ast("min ( 1 ,2 )") == {"min": [n(1), n(2)]}
    assert _ast("min(max(1, x), 3) - y") == {"-": [{"min": [{"max": [n(1), {"alias": "x"}]}, n(3)]}, {"alias": "y"}]}
    assert _ast("2 * max(1, 2) + 1") == {"+": [{"*": [n(2), {"max": [n(1), n(2)]}]}, n(1)]}


def test_sqrt_takes_one_argument_and_is_not_linear_in_what_varies():
    from modplan.grammar import degree, piecewise
    distance = "sqrt((x1 - x0) * (x1 - x0) + (y1 - y0) * (y1 - y0)) / v + v / a"
    assert _ast("sqrt(a + 1)") == {"sqrt": [{"+": [{"alias": "a"}, n(1)]}]}
    assert _ast("sqrtx") == {"alias": "sqrtx"}
    for text, position in (("sqrt(1, 2)", 9), ("sqrt()", 5), ("sqrt 4", 5)):
        with pytest.raises(FormulaSyntaxError) as raised:
            parse(text, named=True)
        assert raised.value.position == position, text
    node = parse(distance, named=True)
    assert degree(node, {"v", "a"}) == 2                    # a division by them, as before
    assert degree(node, set()) == 0                         # over places and constants: a number when it is read
    assert degree(parse("sqrt(x0)", named=True), {"x0"}) == 2
    assert not piecewise(parse("sqrt(x0)", named=True), {"x0"})


def test_min_and_max_are_not_names_but_a_name_that_begins_with_them_is():
    assert _ast("minimum + max2") == {"+": [{"alias": "minimum"}, {"alias": "max2"}]}


@pytest.mark.parametrize("text, position", [
    ("max(1)", 5), ("min()", 4), ("min(1,)", 6), ("max 1", 4), ("max", 3), ("min(1, 2", 8), ("min(1 2)", 6), ("1, 2", 1), ("max(,1)", 4),
])
def test_a_syntax_error_in_a_function_carries_its_position(text, position):
    with pytest.raises(FormulaSyntaxError) as raised:
        parse(text, named=True)
    assert raised.value.position == position


@pytest.mark.parametrize("text, value", [("1.5e-3", 0.0015), ("2E+2", 200.0), ("1e3", 1000.0), ("007", 7.0), ("0.25", 0.25)])
def test_numbers_have_a_fraction_and_an_exponent(text, value):
    assert _ast(text) == n(value)


def test_whitespace_between_tokens_is_ignored():
    assert _ast("  a+\tb \n") == _ast("a + b")


@pytest.mark.parametrize("text, position", [
    ("", 0), ("2 +* 3", 3), ("(1 + 2", 6), ("1 2", 2), ("1 + 2)", 5), ("2 $ 3", 2), (".5", 0), ("2.", 1), ("2e", 1),
    ("a +", 3), ("+ 1", 0), ("* 2", 0), ("3x", 1),
])
def test_a_syntax_error_carries_its_position(text, position):
    with pytest.raises(FormulaSyntaxError) as raised:
        parse(text, named=True)
    assert raised.value.position == position


def test_a_group_in_brackets_is_marked_and_a_chain_is_not():
    chain, group = parse("a + b + c", named=True), parse("a + (b + c)", named=True)
    assert not chain.left.bracketed and group.right.bracketed and not group.bracketed
    assert parse("(a + b) + c", named=True).left.bracketed
    assert chain != group

