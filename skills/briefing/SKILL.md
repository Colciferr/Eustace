---
name: briefing
description: Build a short PowerPoint briefing from documents or notes, with a bottom-line slide first and speaker notes.
parameters:
  - name: source
    ask: Which documents or notes is the briefing built from?
    required: true
  - name: audience
    ask: Who is the audience?
    options: [Flight leadership, Squadron commander, Working group]
  - name: time
    ask: How long do they have?
    options: [5 minutes, 15 minutes, "Read-ahead, no talking"]
---
# Build a briefing

1. Ask with `ask_user`, unless the request says so:
   - who the audience is (options such as "Flight leadership", "Squadron commander", "Working group");
   - how long they have (options such as "5 minutes", "15 minutes", "Read-ahead, no talking").
   Plan about one slide per two minutes, and never more than 10 slides unless asked.
2. Ask whether there's an office template (.potx or a past .pptx) to use, and use it when there is.
3. Read the source documents or notes. Keep a list of where each fact came from.
4. Lay out the deck:
   - Slide 1: the title, and who is briefing whom.
   - Slide 2: the bottom line, meaning the decision, request, or key takeaway.
   - Then one idea per slide, at most five short bullets each, with numbers wherever the sources have them.
   - Last slide: the decision or next steps, with owners and dates if known.
   - Speaker notes on each slide with the detail and the source of each fact.
5. Show the outline with `propose_plan` before building. Then build it with `write_pptx`, or with `edit_pptx` when changing an existing deck.
6. Say where the file is saved, and list any facts you couldn't find so the user can fill them in.
