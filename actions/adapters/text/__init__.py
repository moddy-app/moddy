"""Prefix commands: the text twin of every slash command (MDY-190).

Next to ``actions/adapters/slash.py``: a command is declared once, with
``app_commands``, and this package makes ``!ban @someone 7d spam`` call the
very same callback as ``/ban``. Nothing here knows a command by name.

==================  ====================================================
``catalogue.py``    every command of the bot, found by any of its names
``parser.py``       ``@someone 7d spam`` -> the declared parameters
``permissions.py``  what Discord enforces for ``/ban``, enforced for ``!ban``
``interaction.py``  the message, seen by the callback as an interaction
``views.py``        the "Open" button of forms and private answers
``dispatcher.py``   the path of one message, ``bot.text_commands``
==================  ====================================================

See docs/guides/TEXT_COMMANDS.md.
"""
