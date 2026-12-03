---
name: sales-followups
description: Following up sales leads and prospects - a lead list, spotting who's gone quiet in their email, the next message drafted for each, a fresh reason to reach out from the lead's news or role change. Use when they ask about leads, prospects, follow-ups, a pipeline, or who to chase.
---

# Sales follow-ups

`<ken>` is the exact command in your instructions. Their Gmail and Google Sheets are connected apps; lookups about a
person or company come from the live data tools (the `live-data` skill: how to search and the money rules).

## Set up (once)

What they sell, to whom, the price range and what a good next step is (a call, a demo, a reply). Save it to memory.
Keep the lead list in a Google Sheet they can see (name, company, email, stage, last contact, next step), or in your
memory until they connect Sheets.

## Every morning

1. For each open lead, find the latest thread in Gmail: who wrote last and when.
2. Gone quiet: they wrote last and it's been 3+ business days (or whatever they prefer). List those first.
3. For each, draft the next message in their voice, short, fitting that thread. Lead with a fresh reason to write when
   there is one: the company's news, a new role, a funding round (`<ken> --tools search "company news"` or "person
   profile"), never a bare "just checking in".
4. Update the sheet's last contact and next step.

## Rules

One approved draft at a time, never bulk or automated sequences, never emailing people they didn't add. Nothing sends
without their yes to that exact message. Say what lookups will cost before running more than a few.
