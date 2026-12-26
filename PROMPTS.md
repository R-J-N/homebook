# Prompts for Claude Code

Send one at a time. Move on only when the last step works.

## 1. Tonight: set up
```
Read CLAUDE.md and everything in docs/, including the pictures in docs/design/.

First, tell me in a few lines what we are building. List anything in the spec that is unclear or contradicts itself, and ask me about it.

Then do only the "Fri 25, tonight" part of docs/PLAN.md:
- api/ with FastAPI and GET /api/health
- web/ with React, TypeScript and Vite, showing the Home screen from docs/design/1-home.png
- the first migration with every table in the spec
- a seed script with the made-up data from docs/test-phrases.md
- a README saying what Homebook is and how to run it

Do not call Sarvam yet. Show me how to run it, check that it runs, then commit.
```

## 2. Saturday, first thing: test the voice
```
Write a script that sends every file in recordings/ to Sarvam speech to text. Check the docs for the current call first. Run each file in both transcribe and codemix mode, with our product and customer names as key terms. Print the results side by side so I can judge which is better.
```

## 3. Saturday: orders by voice
```
Plan the voice order flow from docs/SPEC.md, from the mic button to a saved order. Show me the plan and the exact JSON fields before writing code.

Write the tests first, using the table in docs/test-phrases.md, with a fake Sarvam so they run without the internet. Then build the flow and the "Is this right?" screen. Nothing may be saved before she taps Correct.
```

## 4. Sunday: what's coming up, and reminders
```
Build "Coming up" and "All orders" to match the design. Then build phone notifications and /api/tick. A reminder must never be sent twice, even if tick runs twice at the same moment. Give me steps to test it on my own phone.
```

## 5. Sunday: questions
```
Build the three question types in docs/SPEC.md. The model only picks the type and fields. Our code runs the query and returns the order IDs it used. Test that the parts always add up to the total. Then build the answer screen from docs/design/8-answer.png, with lines to the matching orders.
```

## 6. Sunday: put it online
```
Help me put this online with a hosted Postgres. The mic needs HTTPS. Check that no keys or private details are in the repo or its history. Tell me each thing I need to do myself.
```

## When something breaks
```
This happened: [what you did]. I expected: [what]. I got: [exact error or screenshot].
Find the cause before changing anything, and tell me what it was.
```

## Before you submit
```
Review the whole project like a strict hackathon judge. Try to break the demo. List the problems, worst first, and fix only the ones that could spoil the demo.
```
