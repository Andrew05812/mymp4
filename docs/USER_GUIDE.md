# User Guide

The tg-video Mini App is a panel for managing which Telegram channels and
group chats are watched, and where their videos are forwarded.

## Opening

Open the bot's Mini App. It loads from the public Worker URL.

## Status and stats

The top bar shows the Telegram connection. The stat grid shows the total
number of sources, split into channels and groups, plus assigned and
unassigned counts and the number of categories.

## Categories

Categories define where videos go. Each category has:

- a name;
- a forum topic ID (positive integer) in the destination supergroup;
- a minimum video duration in seconds.

Add a category with "+ New". Edit or delete with the buttons on the
category card. Deleting a category warns how many source assignments will
be removed.

## Sources

Sources are channels and groups. Each card shows the title, a channel /
group badge, the Telegram ID, member count, and the assigned category.

Use search by name or ID to filter, the type and assignment selects, and
the sort dropdown. "Reset filters" clears them.

## Assigning

- Per source: pick a category from the dropdown on the card.
- Bulk: tap the check box on each source, then use the bottom bar to
  assign all selected to one category or to unassign them.

Selecting a category in the bottom bar lets you pick by number.

## Refreshing

"Refresh" re-enumerates the Telegram dialog list. The result is cached for
five minutes to avoid excess load on Telegram.

## Videos

A video is forwarded when:

- it comes from an assigned source (channel or group);
- it is a real video (not a gif or video note);
- it is at least as long as the category minimum;
- it has not already been forwarded (deduplication).

Videos land in the configured forum topic of the destination group.
