---
name: draft-email
description: Draft a new email or a reply in Outlook, from what the user describes or an email they copied. The draft opens for them to review and send.
parameters:
  - name: email
    ask: What should the email say, and who is it for?
    required: true
  - name: tone
    ask: What tone?
    options: [Formal, Friendly but professional, Short and direct]
---
# Draft an email

Eustace can't read email bodies or recipients (Outlook security), and it never sends email.

1. If this is a reply and the user hasn't given you the original, ask them to open the email, select the text, copy it (Ctrl+C), and tell you when it's done. Then call `read_clipboard`.
2. If anything that changes the email is unclear, ask with `ask_user`, one question at a time, at most two:
   - the goal (inform, ask for something, decline, follow up);
   - the tone, with options such as "Formal", "Friendly but professional", "Short and direct".
3. Write the email:
   - A subject line that says what it's about and any action or date, such as "ACTION: Leave schedule inputs due 5 Dec".
   - The bottom line or request in the first two sentences.
   - Short paragraphs, plain words, and a clear ask with a date if one is needed.
   - No signature block unless the user gives one; Outlook usually adds it.
4. Show the draft in the reply. When the user is happy with it, call `create_draft_email`. Put the people it's for in `to_hint`, since recipients can't be filled in automatically. Remind the user to check the recipients and send it themselves.

If the email contains personal information, add "CUI" handling marks the way the user's office does; ask if you aren't sure.
