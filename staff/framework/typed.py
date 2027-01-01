"""The card actions that can also be typed, for when speed matters.

``@Moddy m.rank @someone support`` does what the card button does. Only what is
quicker typed than clicked is here; everything else stays a button. The value is
what to type after the command.
"""

TYPED = {
    # Team tools (on the server itself, except for the ids)
    "t.invite": "<server>",
    "t.mutual_servers": "<@user>",
    "t.page": "",
    "t.config": "",
    "t.access": "[team|manager]",
    "t.see": "[grant|revoke]",
    "t.ticket": "[server] <reason>",
    "t.role": "[server] [team|manager|both]",
    "t.role_delete": "[server] [team|manager|both]",
    # Moderation
    "mod.case.create": "<@user> | guild <server>",
    "mod.case.view": "<ref>",
    "mod.case.list": "<@user> | guild <server>",
    "mod.case.note": "<ref>",
    "mod.case.close": "<ref>",
    "mod.global.apply": "<@user> [server…]",
    "mod.global.view": "<id|ref>",
    "mod.global.lift": "<id|ref> [reason]",
    "mod.altguard.link": "<@user> <server>",
    "mod.altguard.verify": "<@user> <server>",
    "mod.altguard.unverify": "<@user> <server>",
    "mod.interserver_delete": "<message id>",
    # Management
    "m.rank": "<@user> <role>",
    "m.unrank": "<@user>",
    "m.staff": "<@user>",
    "m.badge": "<@user>",
    "m.privacy": "<@user>",
    "m.refresh_subscription": "<@user>",
    "m.stripe.trial": "<@user> <email> [monthly|yearly] [days]",
    "m.stripe.cancel": "<@user> [now]",
    "m.stripe.resume": "<@user>",
    "m.stripe.refund": "<@user> [payment] [cents]",
    "m.customization.grant": "<server> [add|remove]",
}

#: Typed commands whose code wants a user object, not the typed id.
USER_OBJECT = frozenset({"m.rank", "m.staff", "m.badge"})


def typed_words(command) -> str:
    """What follows the mention: ``mod.case create``, ``m.rank``."""
    prefix = command.command_type.value
    if command.group:
        return f"{prefix}.{command.group} {command.name}"
    return f"{prefix}.{command.name}"
