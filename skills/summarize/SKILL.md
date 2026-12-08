---
name: summarize
description: Summarize one or more documents (PDF, Word, Excel, PowerPoint) for a reader, with each point traced to its source.
parameters:
  - name: documents
    ask: Which files or folder should be summarized?
    required: true
  - name: reader
    ask: Who is the summary for?
    options: [Just me, My supervisor, The commander, A briefing slide]
---
# Summarize documents

1. Find the documents. If the user named a folder or files, list or search there. If they didn't, ask which ones with `ask_user`, offering the likely folders (Downloads, Documents, Desktop) as options.
2. Unless the request already says so, ask one question with `ask_user`: who the summary is for, with options such as "Just me", "My supervisor", "The commander", "A briefing slide". Pick the length from the answer: a few bullets for slides, about one page for leadership, more detail for the user themselves.
3. Read each document. If a result says it was truncated, read the rest in parts, or tell the user which part you used.
4. Write the summary:
   - Lead with the bottom line: what the reader needs to know or do.
   - Then the key points, each ending with its source in brackets, such as [TDY_Report_Mar.pdf, p. 3].
   - Then dates, deadlines, costs, and open questions, if the documents have them.
   - Note anything the documents disagree on.
5. Show the summary in the reply. Offer to save it as a Word document or copy it to the clipboard; save only if the user says yes.

Never add facts that aren't in the documents. If a document has no readable text (for example a scanned PDF), say so instead of guessing.
