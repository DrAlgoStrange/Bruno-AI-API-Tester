# Bruno API Tester 🔬

A Flask + LangChain web app that reads Bruno (`.bru`) API collections
from a Bitbucket repository, executes every selected endpoint, and generates
an AI-powered summary report using Claude via AWS Bedrock.

---

## Features

- 🔐 Authenticated Bitbucket repo access (username + app password)
- 📁 Folder tree with checkboxes — pick exactly which `.bru` files to test
- ⚡ Parallel-friendly HTTP executor that respects each file's method, auth, headers and body
- 🤖 Claude (claude-sonnet via Bedrock) generates a markdown summary report
- 📊 Pass/Fail stats, latency per endpoint, error details

---

## Quick start

### 1. Clone / copy the project

```bash
cd bruno_tester
```

### 2. Create a virtual environment

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment variables

```bash
cp .env.example .env
# Edit .env with your AWS credentials
```

Or export directly:

```bash
export AWS_ACCESS_KEY_ID=...
export AWS_SECRET_ACCESS_KEY=...
export AWS_REGION=us-east-1
```

> **AWS IAM permissions required:**
> `bedrock:InvokeModel` on resource `arn:aws:bedrock:*::foundation-model/anthropic.claude-sonnet-4-20250514-v1:0`

### 5. Run the app

```bash
python app.py
```

Open `http://localhost:5000` in your browser.

---

## Bitbucket setup

1. Go to **Bitbucket → Personal settings → App passwords**
2. Create an app password with **Repositories: Read** scope
3. Use your Bitbucket **username** (not email) and the app password in the UI

---

## Expected `.bru` file structure

```
meta {
  name: CR11
  type: http
  seq: 1
}

post {
  url: https://your-api.example.com/v1/endpoint
  body: json
  auth: basic
}

auth:basic {
  username: your_username
  password: your_password
}

body:json {
  {
    "Root": {
      "TransactionType": "StepComplete",
      "AUFNR": "2000000327"
    }
  }
}
```

---

## Project structure

```
bruno_tester/
├── app.py              # Flask app + LangChain + all logic
├── requirements.txt
├── .env.example
├── README.md
└── templates/
    └── index.html      # Single-page UI
```

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `401 Unauthorized` from Bitbucket | Check username (not email) and app password scope |
| `No .bru files found` | Make sure `.bru` files are inside subdirectories (not the root) |
| Claude returns an error | Verify `AWS_REGION` and that the model is enabled in Bedrock console |
| Connection refused on endpoint | The `.bru` URL might be a dev/test endpoint not reachable from your machine |
