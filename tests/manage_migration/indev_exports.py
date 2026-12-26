"""Exports of the modules still in development in Moddy, in Manage's own shapes."""

GUILD = 100000000000000001
TEXT, LOGS, CREATOR, FORUM, CATEGORY, TICKET1, TICKET2, MAIL, WAITING = range(200000000000000001,
                                                                          200000000000000010)
STAFF, ADMIN, MEMBER = 300000000000000001, 300000000000000002, 300000000000000003
USER, OTHER = 400000000000000001, 400000000000000002

CHANNELS = {TEXT: "text", LOGS: "text", CREATOR: "voice", FORUM: "forum", CATEGORY: "category",
            TICKET1: "text", TICKET2: "text", MAIL: "text", WAITING: "voice"}
ROLES = frozenset({GUILD, STAFF, ADMIN, MEMBER})


def s(value):
    return str(value)


def _rule(action="delete", **extra):
    return {"enabled": True, "action": action, "timeoutDurationMs": 600000, "ignoredUsers": [],
            "ignoredRoles": [], "ignoredChannels": [], "ignoredCategories": [], **extra}


AUTOMOD = {
    "enabled": True,
    "global": {"ignoredUsers": [s(USER)], "ignoredRoles": [s(STAFF)], "ignoredChannels": [s(TEXT)],
               "ignoredCategories": [], "ignoreAdmins": True, "logChannelId": s(LOGS),
               "progressiveSanctions": {"enabled": True, "steps": [
                   {"action": "delete"}, {"action": "warn"},
                   {"action": "timeout", "timeoutDurationMs": 300000}]}},
    "antiSpam": _rule("timeout", maxMessages=5, perSeconds=5),
    "antiMentions": _rule("warn", maxMentions=5, includeEveryoneHere=True),
    "antiCaps": _rule(minLength=10, maxPercent=70),
    "antiLinks": _rule(mode="custom", allowedDomains=[], blockedDomains=["bad.example"]),
    "antiInvites": _rule(),
    "antiEmojis": _rule(maxEmojis=10),
    "antiDuplicate": _rule(maxRepeats=3, perSeconds=30),
    "antiRepeatedCharacters": _rule(maxRepeats=10),
    "antiBadWords": _rule("timeout", words=["Mauvais", "vilain"], whitelist=["vilaine"],
                          ignoredRoles=[s(MEMBER)]),
    "antiTokenGrab": _rule("ban"),
    "antiCompromisedAccount": _rule("timeout", minChannels=3, perSeconds=60),
    "antiPermsAbuse": _rule("none"),
    "discordNative": {"enabled": True, "ruleId": "123456789012345678", "words": ["interdit"],
                      "exemptRoles": [], "exemptChannels": []},
    "nicknameCleaner": {"enabled": False},
}

ANTIRAID = {
    "enabled": True,
    "massJoin": {"enabled": True, "threshold": 15, "windowSeconds": 8, "action": "ban"},
    "youngAccounts": {"enabled": True, "minAccountAgeDays": 7, "threshold": 5,
                      "windowSeconds": 30, "action": "kick"},
    "suspicious": {"enabled": True, "sameAvatarThreshold": 4, "sameNamePatternThreshold": 5,
                   "action": "alert"},
    "lockdown": {"durationSeconds": 120, "autoLift": True, "kickNewJoins": False,
                 "notifyMembers": True},
    "whitelist": {"enabled": False, "userIds": [], "roleIds": []},
    "logChannelId": None, "notificationChannelId": s(LOGS), "pingRoleOnRaid": s(STAFF),
}

RECRUITMENT = {
    "config": {
        "enabled": True, "cooldownDays": 7, "staffRoles": [s(STAFF)],
        "permissions": {"manageForms": [], "review": [s(STAFF), s(USER)], "admin": [s(ADMIN)]},
        "panel": {"title": "Recrutement", "desc": "Postulez", "color": "#5865F2",
                  "channelId": s(TEXT), "messageId": "500000000000000001"},
        "buttons": [
            {"id": "btn_1", "label": "Modérateur", "channelId": s(TEXT), "formKey": "mod",
             "logsChannelId": s(FORUM), "active": True, "destinationType": "forum",
             "pingRoleId": s(STAFF), "acceptRoleId": s(MEMBER)},
            {"id": "btn_2", "label": "Modérateur", "formKey": "mod", "active": True,
             "destinationType": "channel", "logsChannelId": s(LOGS)},
        ],
        "templates": {"accept": "Bravo {user}"}, "logsChannelId": None,
    },
    "forms": [{"key": "mod", "data": {"title": "Modération", "description": "Aider", "questions": [
        {"id": "q1", "type": "short_text", "label": "Âge", "required": True},
        {"id": "s1", "type": "section", "label": "Suite"},
        {"id": "q2", "type": "checkbox", "label": "Jours", "options": ["Lundi", "Mardi"]},
        {"id": "q3", "type": "linear_scale", "label": "Niveau", "scaleMin": 1, "scaleMax": 5},
        {"id": "q4", "type": "file_upload", "label": "CV"}]}}],
    "applications": [
        {"id": "a1", "formKey": "mod", "buttonId": "btn_1", "userId": s(USER), "username": "ana",
         "status": "reviewing", "submittedAt": 1790000000000, "answers": {
             "q1": "20", "q2": ["Lundi"], "q3": 4}, "votes": {"up": [s(OTHER)], "down": []},
         "notes": [], "history": []},
        {"id": "a2", "formKey": "mod", "buttonId": "btn_gone", "userId": s(OTHER),
         "username": "bob", "status": "accepted", "submittedAt": 1780000000000,
         "closedAt": 1780100000000, "decidedBy": s(USER), "answers": {"q1": "30", "old": "x"}},
    ],
}

VOICE = {
    "config": {"enabled": True, "creationChannelId": s(CREATOR), "categoryId": s(CATEGORY),
               "categoryMode": "existing", "defaultName": "🔊・{displayname}", "defaultLimit": 5,
               "maxLimit": 20, "defaultLocked": False, "ownerOnly": False, "allowRename": True,
               "allowLimit": True, "allowLock": True, "allowKick": True, "allowBan": False,
               "allowTransfer": True, "allowHide": True, "deleteDelay": 30,
               "maxChannelsPerUser": -1, "ownerLeaveBehavior": "delete", "logsEnabled": True,
               "logsChannelId": s(LOGS), "adminRoleIds": [s(STAFF)], "roleLimits": {},
               "creationCooldownSeconds": 0, "waitingRoomEnabled": False},
    "channels": [{"channelId": s(WAITING), "ownerId": s(USER), "name": "Salon de ana",
                  "userLimit": 4, "locked": True, "hidden": False, "createdAt": 1798000000000,
                  "members": [{"userId": s(OTHER), "permission": "manager"}]}],
}

TICKETS = {
    "config": {
        "panelType": "multi", "openingType": "select", "logsChannelId": s(LOGS),
        "maxOpenTicketsPerUser": 2, "autoCloseHours": 48, "blacklist": [],
        "setupEmbed": {"title": "Support", "description": "Ouvrez un ticket", "color": "#ff0000"},
        "categories": [{"index": i, "name": f"Cat {i}", "buttonLabel": f"Cat {i}", "emoji": "🎫",
                        "description": "Aide", "discordCategoryId": s(CATEGORY),
                        "accessRoles": [s(STAFF)], "adminRoles": [s(ADMIN)],
                        "pingRoles": [s(STAFF)], "channelNameFormat": "aide-{user}",
                        "welcomeEmbed": {"title": "Bienvenue", "description": "Expliquez."}}
                       for i in range(6)],
    },
    "panels": {"channelId": s(TEXT), "messageId": "500000000000000002"},
    "open": [{"channelId": s(TICKET1), "authorId": s(USER), "categoryName": "Cat 0",
              "categoryIndex": 0, "status": "open", "claimedBy": s(OTHER), "isDraft": False,
              "escalated": False, "createdAt": 1797000000000},
             {"channelId": s(TICKET2), "authorId": s(USER), "categoryName": "Cat 5",
              "categoryIndex": 5, "status": "closed", "isDraft": False,
              "createdAt": 1797000000000, "closedBy": s(OTHER)}],
}

MODMAIL = {
    "config": {
        "enabled": True, "setupComplete": True, "categoryId": s(CATEGORY),
        "logsChannelId": s(LOGS), "pingRoles": [s(STAFF)], "staffRoles": [s(STAFF)],
        "permissions": {"reply": [s(STAFF)], "manage": [s(STAFF)], "admin": [s(ADMIN)]},
        "panelType": "multi", "ticketNameFormat": "mm-{user}", "maxOpenTicketsPerUser": 1,
        "welcome": {"title": "Support — {guild}", "color": 0x7281DF},
        "openingPrompt": "Décrivez votre demande sur {guild}.",
        "categories": [{"id": "gen", "label": "Général", "emoji": None, "description": ""}],
        "announce": {"channelId": s(TEXT), "title": "Besoin d'aide ?", "description": "Écrivez."},
    },
    "open": [{"id": "ab12cd34", "number": 7, "channelId": s(MAIL), "userId": s(USER),
              "categoryId": "gen", "status": "open", "claimedBy": None, "priority": True,
              "openedAt": 1797500000000,
              "notes": [{"authorId": s(OTHER), "text": "Déjà vu", "at": 1797500100000}]}],
}
