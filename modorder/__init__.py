"""modorder: the order manager (plan D56, 4.16).

An order says what to make (a product type AAS), how many, from where to where, by when, and which units are
sampled. The manager owns its life, Created → Checked → Scheduled → Released → Running → Finished (or Refused,
Aborted), as the only writer of its Order AAS, between a GUI that creates orders and a backend that runs them:
bt-controller with its behaviour trees (``modorder.backends``), the agents of AAS-MAS later. What an MES does at
level 3 of ISA-95 for one line, kept small: product definition (the pinned Process AAS), dispatching, tracking.
"""
