"""modorder: the order manager (plan D56, 4.16).

An order says what to make (a product type AAS), how many, from where to where, by when, and which units are
sampled. The manager owns its life, Created → Planning → Checked → Scheduled → Released → Running → Finished (or
Refused, Aborted), as the only writer of its Order AAS, between a GUI that creates orders and a backend that runs
them: bt-controller (``modorder.backends``) or the agents of AAS-MAS (``modorder.agents``). The order's Process AAS, the precedence
graph its units go through, is planned for it from the product's Bill of Process and the order's nests
(``modorder.planning``). What an MES does at level 3 of ISA-95 for one line, kept small: product definition,
dispatching, tracking.

Orders can wait in a queue (``modorder.queueing``, plan D85). What the line needs before each of them, modules at other places or
filled up again, is planned as a task of an operator (``modorder.changeover``) from what the orders before it leave; where the
modules are and what they hold is read and entered in ``modorder.modules``.
"""
