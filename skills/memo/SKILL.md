---
name: memo
description: Write an Air Force official memorandum, talking paper, or bullet background paper as a Word document, using the office's template when there is one.
parameters:
  - name: kind
    ask: Which kind of document?
    options: [Official memorandum, Talking paper, Bullet background paper, Point paper]
    required: true
  - name: subject
    ask: What is it about?
    required: true
  - name: for
    ask: Who is it for (MEMORANDUM FOR)?
  - name: source
    ask: Which notes or documents should it be written from?
---
# Write a memo or staff paper

1. Ask whether the office has a Word template for it, with options such as "Yes, I'll give you the file" and "No, use a standard layout". With a template, read it and use `fill_docx_template`. Without one, use `write_docx` and follow the standard layout for that document type in DAFH 33-337, The Tongue and Quill (the official memorandum is in Chapter 14).
2. Collect who it's from (FROM) before writing, if the request doesn't say. Use the user's notes or documents when they point to them.
3. Write in the Air Force style: bottom line first, short paragraphs, active voice, plain words, numbered paragraphs for a memo. For bullet papers, one idea per bullet and results over activities.
4. Propose the plan with `propose_plan` before saving the document, then save it where the user wants it (default: next to their source notes).
5. After saving, say where the file is and list anything the user still has to fill in, such as the signature block, office symbol, or date.
6. To change a document that already exists, use `edit_docx`, which keeps its formatting. Don't rewrite it with `write_docx`.

Don't invent names, ranks, office symbols, or dates. Leave a clearly marked blank, such as [OFFICE SYMBOL], when you don't have one.
