"""Feature cores: the logic behind the modules and commands, one package per feature.

A core holds the rules of a feature (scales, detection, parsing, rendering), apart
from the Discord wiring, which stays in ``cogs/`` (commands, events), ``modules/``
(server configuration), ``services/`` (orchestration) and ``utils/`` (views).

A new feature's core goes here, never at the root of the repository. Keep this
file free of imports: importing one core must not load the others.
"""
