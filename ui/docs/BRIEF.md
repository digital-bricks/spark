# Brief

## What this app is

The window of Spark, a desktop app for creators who record their screen in OBS: the projects, one project (its transcript, its cut list, its outputs, what Claude is doing), and a review player for the drafts Claude sends. The video work happens in Spark's local engine, driven by the creator's AI chat app through Spark's MCP; this window shows it and lets the creator review and approve.

## Who uses it

Creators who record tutorials, courses and demos in OBS (the screen alone, or the screen and a camera side by side): YouTube tutorials, courses, eLearning. They open Spark to drop in a recording, follow what Claude is doing with it, watch the drafts Claude sends, name a moment to change, and approve a draft so Claude can render the final.

## Deliberately out of scope

- Editing the video by hand in this window: the creator's AI does the cutting through the MCP; the window shows, reviews and approves
- Uploading to YouTube (v3)
- Payments and plan pages (with Stripe)
- The dub's script review and the slide overrides screens (after HC-009)
- Settings beyond what v1 needs (HC-041 comes later)
- Anything in the cloud: no video, audio or transcript leaves the machine except what Gemini needs, through the relay

