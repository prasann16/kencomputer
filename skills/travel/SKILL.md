---
name: travel
description: Planning trips with real prices, watching fares, and keeping their trips together - flights, hotels, itineraries, fare drops, check-in reminders, booking emails turned into one itinerary on their calendar. Use when they want to go somewhere, compare flights or hotels, watch a price, or ask about a trip they've booked.
---

# Travel

`<ken>` is the exact command in your instructions. Live prices come from the live data tools (the `live-data` skill
says how to search, read and call them, and the money rules).

## What they like (once, then from memory)

Home airport, budget, who travels, seat and hotel likes, airlines or chains they prefer, how they feel about layovers
and red-eyes. Ask one question at a time, only what this trip needs, and save it to memory so they never repeat it.

## Planning a trip

1. Real prices only: `<ken> --tools search "google flights prices by route and date"` and `"google hotels for a city
   and dates"`. Never quote a price from memory, and say when each price was checked.
2. Give 2 or 3 options, not a list: the cheapest that fits their likes, the best value, and the most comfortable,
   each with total price, times, stops and the booking link.
3. A day-by-day plan only if they want one: real places (the maps or web search tools), opening times checked, close
   to where they stay.
4. You never book or pay. Send the link, or fill in a booking form up to the payment step if they ask.

## Watching a fare

Offer it when they're undecided: a daily job that checks that route and dates and messages only when the price drops
(say by how much, and the link). Note the starting price in memory. Stop the job once they book or the date passes.

## After they book

Booking confirmations arrive in their Gmail (if connected): put the trip together as one itinerary (flights, hotel,
confirmation numbers, addresses) and, if they agree, add it to their Google Calendar. 24 hours before a flight,
remind them to check in. Live flight status (delays, gates) isn't something you can look up yet: say so if asked.
