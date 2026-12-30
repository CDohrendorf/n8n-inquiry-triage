# n8n Inquiry Triage

Two n8n workflows that sort customer inquiries with Gemini and draft a reply. A person approves, edits or rejects every reply. All data is made up, and the demo never sends an email.

## How it works

1. **Inquiry intake:** public form → build prompt → Gemini 3.5 Flash-Lite → validate the answer → save as `pending`
2. **Human review:** login → oldest pending inquiry → edit the reply → approve or reject

- The AI can only fill a pending row. Approval happens in a separate workflow that needs an n8n login.
- If the model is down or returns something invalid, the inquiry is still saved and flagged for manual handling.
- A decision only applies while the inquiry is pending, so a late second reviewer cannot overwrite it.

## Run it

Needs Docker and a [Gemini API key](https://aistudio.google.com/apikey).

```bash
docker compose up -d
docker compose cp workflows n8n:/tmp/workflows
```

Open http://localhost:5678 and create the owner account. Then:

```bash
docker compose exec n8n n8n import:workflow --separate --input=/tmp/workflows
```

In n8n:

1. Open `1 - Inquiry intake`, then the node `Classify and draft`.
2. Create a new **Header Auth** credential. Name: `x-goog-api-key`, value: your key. Select it in the node and save.
3. Publish both workflows.

- Customer form: http://localhost:5678/form/inquiry
- Review: http://localhost:5678/form/review

## Test it

```bash
python3 tests/run_tests.py          # workflow logic, stub AI
python3 tests/run_tests.py --real   # triage with Gemini, reads GEMINI_API_KEY
```

Both need Linux, Python 3.8+ and free ports 5688, 5689 and 11499. They start a throwaway n8n container and remove it afterwards. The real test stops before its total cost passes $0.08.

## Limits

- Inquiries are sent to Google. Check data protection before using real customer data.
- n8n listens on this machine only. Public use would need HTTPS, spam protection and a retention rule for customer data.
- Replies are stored, not sent. An email node after `Record decision` would be the next step.

## About this project

Built with the help of AI coding agents. The tests cover the path from the customer form to the saved decision; the manual setup steps in the n8n editor are not automated.
