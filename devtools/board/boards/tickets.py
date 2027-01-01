"""The tickets module: what the administrators set, what members and staff see."""

from __future__ import annotations

from devtools.board.walk import Walk
from devtools.fakediscord import world as w

LIST, PANEL = "moddy:tickets:cfg:", "moddy:tickets:pnl"
TICKET = "moddy:tickets:ctrl:"


async def board(b: Walk) -> None:
    b.group("Settings")
    await b.settings("Tickets settings", "/config, then Tickets.")
    await b.press("New panel", LIST + "add", on="Tickets settings")
    await b.press("One panel", LIST + "manage", on="Tickets settings", values=["p_buttons"])
    await b.press("Modmail", LIST + "manage", "Tickets opened by private message.",
                  on="Tickets settings", values=["modmail"])
    await b.press("All tickets", LIST + "settings", "Transcripts, ratings, logs: every panel.",
                  on="Tickets settings")

    b.group("One panel")
    await b.press("Panel message", PANEL + "btn:edit:.*", on="One panel")
    await b.press("New category", PANEL + "btn:addcat:.*", on="One panel")
    await b.press("One category", PANEL + "sel:category:.*", on="One panel", values=["c_help"])
    await b.press("Staff server", PANEL + "btn:server:.*", on="Modmail")

    b.group("One category")
    for title, name in (("Permissions", "perms"), ("Who can open", "access"), ("Appearance", "identity"),
                        ("Messages", "messages"), ("Options", "options"), ("Automatic follow-up", "followup")):
        await b.press(title, f"moddy:tickets:catbtn:{name}:.*", on="One category")

    b.group("Members")
    b.posted("Panel with buttons", w.WELCOME)
    b.posted("Panel with a menu", w.GENERAL, control="moddy:tickets:opensel")
    b.posted("Contact message", w.GENERAL, control="moddy:modmail")
    await b.press("Ticket opened", "moddy:tickets:open:.*:c_vip", on="Panel with buttons", who=w.LUCAS)

    b.group("In the ticket")
    channel, staff = b.new_channel(), {"on": "The ticket", "who": w.MODERATOR}
    b.posted("The ticket", channel, "The first message of the channel.", after="Ticket opened")
    await b.press("Claimed", TICKET + "claim", **staff)
    await b.press("Staff thread", TICKET + "staff_thread", **staff)
    await b.press("Participants", TICKET + "participants", **staff)
    await b.press("Escalated", TICKET + "escalate", **staff)
    await b.press("Nudge sent", TICKET + "nudge", **staff)
    b.posted("Nudge", channel, after="Nudge sent")
    await b.press("Ask to close", TICKET + "close_request", **staff)

    b.group("Closing")
    await b.submit("Request sent", ["Everything is settled"], on="Ask to close")
    b.posted("Close request", channel, after="Request sent", control="moddy:tickets:request")
    await b.press("Close", TICKET + "close", **staff)
    await b.submit("Closed", ["Everything is settled"], on="Close")
    await b.pause(8)
    b.posted("Private message", w.LUCAS, "Sent to whoever opened the ticket.", after="Closed")
    b.posted("Log", w.LOGS, after="Closed")
    await b.press("Rating", "moddy:tickets:rate:.*", on="Private message", who=w.LUCAS)
