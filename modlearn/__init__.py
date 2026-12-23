"""modlearn: what the line's actions take, learned from the execution trace (plan D65; execution-model.md 17.11).

Reads each succeeded node's service time and features (its call's inputs and subjects) from the trace (17.10), fits per
resource and capability the Duration the author gave (a Value whole; a Formula's Learnable parameters the runs
determine, its structure never), and writes the result into the LearnedVariables of the resource AAS's Variables, apart
from the authored CapabilityDescription. The scheduler reads it where enough runs stand behind it.

    python -m modlearn --basyx http://<host>:8081 [--since 30d] [--dry-run]
"""
